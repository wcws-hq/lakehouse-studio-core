# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Everything under `/oidc/`, served by the control-plane proxy: the token endpoint with the OAuth 2.0 client credentials grant (RFC 6749 section 4.4) for service principals,
and the routing to the authorization code flow of people (`oauth_u2m.py`: `/oidc/v1/authorize`, the `authorization_code` and `refresh_token` grants, `/oidc/v1/revoke` and the
discovery documents).

    curl -u "$CLIENT_ID:$CLIENT_SECRET" -d "grant_type=client_credentials&scope=all-apis" https://host/oidc/v1/token

The client id is the service principal's application id, the secret one of its OAuth secrets (`app/stores/oauth_m2m.py`). The answer is
`{"access_token", "token_type": "Bearer", "expires_in", "scope"}`; the access token is accepted wherever an API token is, acts as the service principal, and lasts an hour.

* Public by design and not a browser endpoint: nothing here reads a cookie or a session, a request that carries an Origin header is refused, and no CORS header is sent, so a
  page cannot use ambient credentials with it or read its answer. (`/oidc/v1/authorize` is the one page the browser opens; it reads no cookie either and only hands the
  browser on to the consent page, see `oauth_u2m.py`.)
* Errors are RFC 6749 bodies (`{"error", "error_description"}`): `invalid_request` (400), `invalid_client` (401 with `WWW-Authenticate: Basic`), `unsupported_grant_type`,
  `invalid_scope`, `invalid_grant` and `unauthorized_client` (400, the last while API tokens are switched off), `temporarily_unavailable` (429 with `Retry-After`). An unknown
  client id, a wrong secret, an expired or deleted secret and a deactivated service principal all give the same `invalid_client`, in the same time.
* Limits: 300 requests a minute per address, 60 tokens a minute per client id, and a lockout after failures counted over ten minutes: 8 for one client id from one address,
  20 for one address, and 30 for one client id from every address (applied only to an address that has already failed against it, so a stranger guessing cannot lock a
  working client out). A locked-out caller gets 429 with `Retry-After` even with the right secret. Failures against a real client id, successes and lockouts are audited
  (`oauth.token.issue`, `oauth.token.denied`, `oauth.token.lockout`), never the secret.
* Only `scope=all-apis` (or none) is accepted; any other scope is `invalid_scope`. What `all-apis` grants is explained in `app/stores/oauth_m2m.py`. `assume_group` is refused.
"""
import base64
import binascii
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.auth import oauth_http as http
from app.auth import oauth_u2m
from app.auth import store as auth_store
from app.ops import limits
from app.stores import oauth_m2m
from app.stores import settings as settings_store

TOKEN_PATH = "/oidc/v1/token"
IP_RATE, CLIENT_RATE = "300/minute", "60/minute"
_CHALLENGE = {"WWW-Authenticate": 'Basic realm="lakehouse-studio", charset="UTF-8"'}


def _invalid_client() -> Response:
    return http.error(401, "invalid_client", "Client authentication failed.", _CHALLENGE)


def _basic(header: str) -> tuple[str, str] | None:
    """(client id, secret) from an `Authorization: Basic` header; None when there is no Basic header or it is malformed. Another scheme is no client authentication at all."""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        text = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return ("", "")
    client_id, sep, secret = text.partition(":")
    return (client_id, secret) if sep else ("", "")


def _credentials(header: str, form: dict[str, str]) -> tuple[str, str] | str | None:
    """(client id, secret), or the error text when both methods were used, or None when the caller sent no credentials."""
    basic = _basic(header)
    in_body = "client_id" in form or "client_secret" in form
    if basic is not None and in_body:
        return "Send the client credentials in one place: the Authorization header or the request body, not both."
    if basic is not None:
        return basic
    return (form.get("client_id", ""), form.get("client_secret", "")) if in_body else None


def _audit(actor: str, actor_id: str | None, action: str, pid: str | None, client_id: str, outcome: str, ip: str, user_agent: str | None, details: dict[str, Any]) -> None:
    http.audit(actor, actor_id, action, "service_principal" if pid else "oauth_client", pid or client_id[:80], client_id, outcome, ip, user_agent, details)


def _denied(client_id: str, ip: str, user_agent: str | None, result: oauth_m2m.Authenticated) -> None:
    """Count the failure against the address, the client id and the pair, and audit it when the client id is a real service principal (a stranger guessing ids writes
    nothing, only a lockout is recorded)."""
    pair_lock, ip_lock = http.count_failure(client_id, ip)
    if result.principal_id:
        _audit(http.username(result.principal_id), result.principal_id, "oauth.token.denied", result.principal_id, client_id, "denied", ip, user_agent, {"reason": result.reason})
    for name in (pair_lock, ip_lock):
        if name:
            _audit(http.username(result.principal_id), result.principal_id, "oauth.token.lockout", result.principal_id, client_id, "denied", ip, user_agent, {"locked": name})


async def handle(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """ASGI entry for everything under `/oidc/`."""
    if scope["type"] != "http":
        return
    request = Request(scope, receive)
    path = scope["path"]
    if path == TOKEN_PATH:
        response = await _token(request)
    else:
        response = await oauth_u2m.handle_other(request, path)
    await response(scope, receive, send)


async def _token(request: Request) -> Response:
    if request.method != "POST":
        return http.error(405, "invalid_request", "Use POST.", {"Allow": "POST"})
    client = request.scope.get("client")
    ip = client[0] if client else "unknown"
    wait = limits.hit("oauth_token_ip", IP_RATE, ip)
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
    grant = form.get("grant_type")
    if grant is None:
        return http.error(400, "invalid_request", "grant_type is required.")
    if grant in oauth_u2m.GRANT_TYPES:
        return await oauth_u2m.token(request, grant, form, ip)
    if grant != "client_credentials":
        return http.error(400, "unsupported_grant_type", "Supported grant types: client_credentials, authorization_code, refresh_token.")
    if "assume_group" in form:
        return http.error(400, "invalid_request", "assume_group is not supported.")
    if form.get("scope", "").split() and set(form["scope"].split()) != {oauth_m2m.SCOPE}:
        return http.error(400, "invalid_scope", f"The only scope is {oauth_m2m.SCOPE}.")
    creds = _credentials(request.headers.get("authorization", ""), form)
    if isinstance(creds, str):
        return http.error(400, "invalid_request", creds)
    if creds is None:
        return _invalid_client()
    client_id, secret = creds
    if not await run_in_threadpool(lambda: settings_store.token_policy()["enabled"]):
        return http.error(400, "unauthorized_client", "API tokens are turned off by an administrator.")
    wait = http.lock_wait(client_id, ip)
    if wait:
        return http.locked(wait)
    user_agent = request.headers.get("user-agent")
    result = await run_in_threadpool(oauth_m2m.authenticate_client, client_id, secret)
    if result.reason is not None or result.secret is None:
        await run_in_threadpool(_denied, client_id, ip, user_agent, result)
        return _invalid_client()
    wait = limits.hit("oauth_token_client", CLIENT_RATE, result.secret["client_id"])
    if wait is not None:
        return http.locked(wait)
    issued = await run_in_threadpool(oauth_m2m.issue_access_token, result.secret["id"], None if ip == "unknown" else ip)
    if issued is None:  # revoked or deactivated between the check and the insert
        await run_in_threadpool(_denied, client_id, ip, user_agent, oauth_m2m.Authenticated("revoked", None, result.principal_id))
        return _invalid_client()
    auth_store.clear_failures(f"oauth:pair:{client_id.lower()[:64]}|{ip}")
    await run_in_threadpool(_audit, http.username(result.principal_id), result.principal_id, "oauth.token.issue", result.principal_id, client_id, "success", ip, user_agent,
                            {"secret_id": result.secret["id"], "expires_in": issued["expires_in"], "scope": issued["scope"]})
    return JSONResponse(issued, headers=http.NO_STORE)
