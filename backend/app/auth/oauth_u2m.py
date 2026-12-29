# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The browser flow of OAuth user-to-machine access (the authorization code grant with PKCE, as Databricks documents it for `databricks-cli`), served under `/oidc/` by the
control-plane proxy. The stores are in `app/stores/oauth_u2m.py`, the consent routes in `api_oauth.py`.

    GET  /oidc/v1/authorize?client_id=lakehouse-cli&redirect_uri=http://localhost:8020/&response_type=code&state=...&code_challenge=...&code_challenge_method=S256&scope=all-apis+offline_access
    POST /oidc/v1/token      grant_type=authorization_code (code, redirect_uri, code_verifier, client_id) or grant_type=refresh_token (refresh_token, client_id)
    POST /oidc/v1/revoke     token=<refresh or access token>   (RFC 7009)
    GET  /oidc/.well-known/openid-configuration   the server metadata (RFC 8414 fields, also at /oidc/.well-known/oauth-authorization-server)

* One public client, `lakehouse-cli` (no secret). Its redirect addresses are `http://localhost:<port>/` and `http://127.0.0.1:<port>/` with any port (RFC 8252), compared exactly
  otherwise. PKCE with S256 and `state` are required, scopes are `all-apis` (required) and `offline_access` (a refresh token). `assume_group` is refused.
* `/oidc/v1/authorize` reads no cookie and writes nothing but a pending request, which only a signed-in person can answer: it checks the parameters and sends the browser on to the
  consent page (`/authorize?request=...` of the web app), where the existing sign-in (password, second factor, single sign-on, passkey) runs first and the person sees Allow
  and Deny. A request whose client or redirect address is wrong is never redirected anywhere (an error page instead): that would make an open redirect. Any other fault is
  redirected to the validated loopback address as an RFC 6749 error with the state.
* A person who may not hold tokens (deactivated, or one whose account requires a second factor they have not set up) gets no code and no refresh. A refresh token is checked
  again on every use, so deactivating a person or turning the second factor rule on ends their programs at the next refresh, and an access token ends with its hour.
* Failures at the token endpoint are counted per address and per address and client, with the same lockout as the client credentials grant (`oauth_http.py`). Every failure
  answers `invalid_grant` alike; the reason goes to the audit log: `oauth.token.issue` and `oauth.token.refresh` (success), `oauth.token.denied`, `oauth.code.replay` (a spent code
  presented again: its grant ends), `oauth.refresh.reuse` (a used refresh token presented again: the grant ends and the person gets a notice), `oauth.token.lockout`,
  `oauth.grant.revoke`, `oauth.consent.allow` and `oauth.consent.deny` (`api_oauth.py`).
"""
import html
import re
from urllib.parse import parse_qsl, urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.account import access as account_access
from app.auth import config
from app.auth import oauth_http as http
from app.auth import store as auth_store
from app.ops import limits
from app.stores import oauth_u2m as store
from app.stores import settings as settings_store

AUTHORIZE_PATH = "/oidc/v1/authorize"
REVOKE_PATH = "/oidc/v1/revoke"
DISCOVERY_PATHS = ("/oidc/.well-known/openid-configuration", "/oidc/.well-known/oauth-authorization-server")
GRANT_TYPES = ("authorization_code", "refresh_token")
MAX_QUERY_BYTES = 4096
MAX_FIELD_CHARS = 2048
AUTHORIZE_RATE = "30/minute"
_STATE = r"[\x21-\x7e]{1,512}"


def person_reason(pid: str) -> str | None:
    """Why this person may not hold tokens of this flow now (the audit reason), or None. A service principal is not a person here: it has its own client credentials."""
    try:
        p = settings_store.get_principal(pid, "user")
    except settings_store.StoreError:
        return "person_gone"
    if not p["active"]:
        return "person_inactive"
    if account_access.mfa_enrollment_required(pid):
        return "mfa_enrollment_required"
    return None


def _page(status: int, title: str, message: str) -> Response:
    """A plain page for the browser when a request cannot be sent back to its program (the program is not known to be on this computer)."""
    text = (f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>{html.escape(title)}</title>"
            f"<style>body{{font:16px/1.5 system-ui,sans-serif;margin:0;display:grid;min-height:100vh;place-items:center;background:#0b0d10;color:#e8eaed}}"
            f"main{{max-width:30rem;padding:1.5rem}}h1{{font-size:1.25rem;margin:0 0 .5rem}}p{{margin:0;color:#aab0b8}}</style></head>"
            f"<body><main><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p></main></body></html>")
    return HTMLResponse(text, status_code=status, headers={**http.NO_STORE, "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", "Referrer-Policy": "no-referrer"})


def landing_url(redirect_uri: str, params: dict[str, str]) -> str:
    """The validated loopback address with these parameters (`http://localhost:8020/?code=...`, the shape Databricks documents)."""
    return redirect_uri.rstrip("/") + "/?" + urlencode(params)


def failure_redirect(redirect_uri: str, state: str | None, code: str, description: str) -> Response:
    return RedirectResponse(landing_url(redirect_uri, {"error": code, "error_description": description, **({"state": state} if state else {})}), status_code=302, headers=http.NO_STORE)


def _query(request: Request) -> dict[str, str] | None:
    raw = request.scope.get("query_string", b"")
    if len(raw) > MAX_QUERY_BYTES:
        return None
    try:
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=bool(raw), max_num_fields=20, encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None
    out: dict[str, str] = {}
    for key, value in pairs:
        if key in out or len(value) > MAX_FIELD_CHARS:
            return None
        out[key] = value
    return out


async def handle_other(request: Request, path: str) -> Response:
    if path == AUTHORIZE_PATH:
        return await _authorize(request)
    if path == REVOKE_PATH:
        return await _revoke(request)
    if path in DISCOVERY_PATHS:
        return _discovery(request)
    return http.error(404, "invalid_request", "No such OAuth endpoint.")


# ---------------------------------------------------------------- /oidc/v1/authorize

async def _authorize(request: Request) -> Response:
    if request.method != "GET":
        return _page(405, "Not allowed", "Open this address in a browser.")
    client = request.scope.get("client")
    wait = limits.hit("oauth_authorize_ip", AUTHORIZE_RATE, client[0] if client else "unknown")
    if wait is not None:
        return _page(429, "Too many requests", f"Try again in {wait} seconds.")
    if not config.enabled():
        return _page(400, "Sign-in is off", "This server does not require sign-in, so a program cannot ask you to sign it in. Use the server address directly.")
    if not await run_in_threadpool(lambda: settings_store.token_policy()["enabled"]):
        return _page(400, "Tokens are turned off", "An administrator turned off API tokens, and programs cannot sign in as you until they turn them on.")
    q = _query(request)
    if q is None:
        return _page(400, "Invalid request", "The sign-in address is malformed. Start the sign-in again from the program.")
    if q.get("client_id") != store.CLIENT_ID:
        return _page(400, "Unknown application", "This application is not registered with this server.")
    redirect_uri = q.get("redirect_uri", "")
    if not store.valid_redirect(redirect_uri):
        return _page(400, "Invalid redirect address", "The program asked to be sent back to an address that is not allowed. Only http://localhost and http://127.0.0.1 with a port are.")
    state = q.get("state", "")
    if re.fullmatch(_STATE, state) is None:
        return failure_redirect(redirect_uri, None, "invalid_request", "state is required: 1 to 512 visible characters.")
    if q.get("response_type") != "code":
        return failure_redirect(redirect_uri, state, "unsupported_response_type", "Only response_type=code is supported.")
    if "assume_group" in q:
        return failure_redirect(redirect_uri, state, "invalid_request", "assume_group is not supported.")
    if q.get("code_challenge_method") != "S256" or not store.valid_challenge(q.get("code_challenge", "")):
        return failure_redirect(redirect_uri, state, "invalid_request", "PKCE is required: send code_challenge_method=S256 and the code_challenge of a 43 to 128 character verifier.")
    try:
        scopes = store.clean_scopes(q.get("scope", ""))
    except store.InvalidScope:
        return failure_redirect(redirect_uri, state, "invalid_scope", f"Ask for {store.SCOPE_API}, and optionally {store.SCOPE_OFFLINE}, separated by a space.")
    try:
        rid = await run_in_threadpool(store.create_request, redirect_uri=redirect_uri, scopes=scopes, state=state, code_challenge=q["code_challenge"])
    except settings_store.Conflict:
        return failure_redirect(redirect_uri, state, "temporarily_unavailable", "Too many sign-in requests are waiting. Try again in a few minutes.")
    return RedirectResponse(f"{config.frontend_url()}/authorize?{urlencode({'request': rid})}", status_code=302, headers={**http.NO_STORE, "Referrer-Policy": "no-referrer"})


# ---------------------------------------------------------------- /oidc/v1/token (the two grants of people)

def _failed(reason: store.Refused, ip: str, user_agent: str | None, grant: str) -> None:
    """Count a refused code or refresh token against the address, audit it against the person it belonged to, and warn the person when a stolen token was used."""
    pair_lock, ip_lock = http.count_failure(store.CLIENT_ID, ip, client_wide=False)
    pid = reason.principal_id
    name = http.username(pid) if pid else "unknown"
    special = {"code_replayed": "oauth.code.replay", "refresh_token_reused": "oauth.refresh.reuse"}.get(reason.reason)
    if pid:
        http.audit(name, pid, special or "oauth.token.denied", "user", pid, store.CLIENT_ID, "denied", ip, user_agent, {"reason": reason.reason, "grant_type": grant, "grant_id": reason.grant_id})
    if special and pid:
        auth_store.add_notice(pid, "oauth", "A program signed in as you used a sign-in token that it had already used, so Lakehouse Studio ended that sign-in. If this was not you, change your password.")
    for label in (pair_lock, ip_lock):
        if label:
            http.audit(name, pid, "oauth.token.lockout", "user" if pid else "oauth_client", pid or store.CLIENT_ID, store.CLIENT_ID, "denied", ip, user_agent, {"locked": label})


def _issue_audit(issued: store.Issued, grant: str, ip: str, user_agent: str | None, scopes: str) -> None:
    http.audit(http.username(issued.principal_id), issued.principal_id, "oauth.token.issue" if grant == "authorization_code" else "oauth.token.refresh", "user", issued.principal_id,
               store.CLIENT_ID, "success", ip, user_agent, {"grant_id": issued.grant_id, "grant_type": grant, "scope": scopes, "expires_in": issued.body["expires_in"]})


def _field(form: dict[str, str], name: str) -> str | None:
    value = form.get(name)
    return value if value and len(value) <= MAX_FIELD_CHARS else None


async def token(request: Request, grant: str, form: dict[str, str], ip: str) -> Response:
    """`authorization_code` and `refresh_token`: the caller (`oauth_endpoint._token`) already checked the method, the Origin header, the form and the address rate."""
    if request.headers.get("authorization") or "client_secret" in form:
        return http.error(400, "invalid_request", f"{store.CLIENT_ID} is a public client: send no client secret and no Authorization header.")
    client_id = form.get("client_id")
    if client_id is None:
        return http.error(400, "invalid_request", "client_id is required.")
    if client_id != store.CLIENT_ID:
        await run_in_threadpool(_failed, store.Refused("unknown_client"), ip, None, grant)
        return http.error(401, "invalid_client", "Unknown client.")
    if not await run_in_threadpool(lambda: settings_store.token_policy()["enabled"]):
        return http.error(400, "unauthorized_client", "API tokens are turned off by an administrator.")
    wait = http.lock_wait(store.CLIENT_ID, ip, client_wide=False)
    if wait:
        return http.locked(wait)
    user_agent = request.headers.get("user-agent")
    address = None if ip == "unknown" else ip
    scope = form.get("scope") if form.get("scope", "").strip() else None
    try:
        if grant == "authorization_code":
            code, redirect_uri, verifier = _field(form, "code"), _field(form, "redirect_uri"), _field(form, "code_verifier")
            if code is None or redirect_uri is None or verifier is None:
                return http.error(400, "invalid_request", "code, redirect_uri and code_verifier are required.")
            if scope is not None:
                store.clean_scopes(scope)
            issued = await run_in_threadpool(store.redeem_code, code, client_id=client_id, redirect_uri=redirect_uri, verifier=verifier, person_check=person_reason, ip=address,
                                             user_agent=user_agent)
        else:
            refresh_token = _field(form, "refresh_token")
            if refresh_token is None:
                return http.error(400, "invalid_request", "refresh_token is required.")
            issued = await run_in_threadpool(store.refresh, refresh_token, client_id=client_id, scope=scope, person_check=person_reason, ip=address, user_agent=user_agent)
    except store.InvalidScope:
        return http.error(400, "invalid_scope", f"The scopes are {store.SCOPE_API} and {store.SCOPE_OFFLINE}; a refresh cannot add one the sign-in did not have.")
    except store.Refused as refused:
        await run_in_threadpool(_failed, refused, ip, user_agent, grant)
        return http.error(400, "invalid_grant", "The code or token is invalid, expired or already used." if grant == "authorization_code" else "The refresh token is invalid, expired or already used.")
    auth_store.clear_failures(f"oauth:pair:{store.CLIENT_ID}|{ip}")
    await run_in_threadpool(_issue_audit, issued, grant, ip, user_agent, issued.body["scope"])
    return JSONResponse(issued.body, headers=http.NO_STORE)


# ---------------------------------------------------------------- /oidc/v1/revoke

async def _revoke(request: Request) -> Response:
    """RFC 7009 for a public client: whoever holds a refresh token or access token of this flow may end its grant. 200 for a token that does not exist, so nothing tells a
    stranger which tokens do."""
    if request.method != "POST":
        return http.error(405, "invalid_request", "Use POST.", {"Allow": "POST"})
    client = request.scope.get("client")
    ip = client[0] if client else "unknown"
    wait = limits.hit("oauth_token_ip", "300/minute", ip)
    if wait is not None:
        return http.locked(wait)
    if request.headers.get("origin"):
        return http.error(400, "invalid_request", "This endpoint is for programs. A browser page cannot call it.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        return http.error(400, "invalid_request", "Send the request as application/x-www-form-urlencoded.")
    raw = await http.body(request)
    if raw is None:
        return http.error(413, "invalid_request", "The request is too large.")
    form = http.form(raw)
    if form is None:
        return http.error(400, "invalid_request", "The request body is not a valid form: repeat no field and send nothing but percent-encoded text.")
    if request.headers.get("authorization") or "client_secret" in form:
        return http.error(400, "invalid_request", f"{store.CLIENT_ID} is a public client: send no client secret and no Authorization header.")
    if form.get("client_id") != store.CLIENT_ID:
        return http.error(401, "invalid_client", "Unknown client.")
    presented = _field(form, "token")
    if presented is None:
        return http.error(400, "invalid_request", "token is required.")
    gone = await run_in_threadpool(store.revoke_token, presented)
    if gone is not None:
        pid, gid = gone
        await run_in_threadpool(http.audit, http.username(pid), pid, "oauth.grant.revoke", "user", pid, store.CLIENT_ID, "success", ip, request.headers.get("user-agent"),
                                {"grant_id": gid, "by": "the program"})
    return Response(status_code=200, headers=http.NO_STORE)


# ---------------------------------------------------------------- discovery

def _discovery(request: Request) -> Response:
    """The server metadata. Only fields RFC 8414 and OpenID Connect Discovery 1.0 define, and only what this server does: no ID tokens, so no `jwks_uri`."""
    if request.method not in ("GET", "HEAD"):
        return http.error(405, "invalid_request", "Use GET.", {"Allow": "GET, HEAD"})
    base = config.api_public_url(str(request.base_url))
    return JSONResponse({
        "issuer": base,
        "authorization_endpoint": f"{base}{AUTHORIZE_PATH}",
        "token_endpoint": f"{base}/oidc/v1/token",
        "revocation_endpoint": f"{base}{REVOKE_PATH}",
        "scopes_supported": list(store.SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
    }, headers={"Cache-Control": "public, max-age=300"})
