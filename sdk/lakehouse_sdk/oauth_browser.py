# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sign in as a person in the browser (OAuth authorization code flow with PKCE, RFC 6749 and 7636, RFC 8252 for a program on the person's own computer).

    tokens = oauth_browser.login("https://studio.example.com")           # opens the browser, waits for Allow
    with Client(url, refresh_token=tokens.refresh_token) as lh: ...

`login` listens on a random free port of 127.0.0.1 only, sends the browser to `{url}/oidc/v1/authorize` with a fresh PKCE challenge and a random `state`, and waits for the
browser to come back to `http://127.0.0.1:<port>/`. Only a request for `/` that names the listener as its host (a web page cannot rebind a name to it) and carries exactly the
`state` it sent counts; anything else gets a 404 or 400 and is ignored. The code is exchanged at `{url}/oidc/v1/token` with the verifier, from the server's own address and
with no Origin header. When no browser can be opened the address is given to `announce` so the person can open it by hand in a browser on this computer (the redirect goes to
this computer's loopback, so the browser must run here).
"""
from __future__ import annotations

import base64
import hashlib
import html
import hmac
import secrets
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .config import normalize_url
from .errors import ApiError, AuthError, BrowserLoginError, ConnectionFailed, detail_text
from .oauth import CLIENT_ID, REVOKE_PATH, TOKEN_PATH, token_headers

SCOPE = "all-apis offline_access"
AUTHORIZE_PATH = "/oidc/v1/authorize"
DEFAULT_TIMEOUT = 300.0
_HTTP_TIMEOUT = httpx.Timeout(30.0)
_PAGES = {
    "ok": ("Signed in", "You can close this tab and go back to the terminal."),
    "denied": ("Not signed in", "You chose Deny. Nothing was shared. You can close this tab."),
    "failed": ("Not signed in", "The server did not finish the sign-in. Go back to the terminal for the reason."),
}


@dataclass
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: float
    scope: str


def new_pkce() -> tuple[str, str]:
    """(verifier, S256 challenge). The verifier is 86 characters of the unreserved set."""
    verifier = secrets.token_urlsafe(64)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def authorize_url(url: str, redirect_uri: str, state: str, challenge: str, scope: str = SCOPE) -> str:
    query = urlencode({"client_id": CLIENT_ID, "redirect_uri": redirect_uri, "response_type": "code", "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "scope": scope})
    return f"{normalize_url(url)}{AUTHORIZE_PATH}?{query}"


class _Listener(HTTPServer):
    allow_reuse_address = False

    def __init__(self, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.state = state
        self.answer: dict[str, str] | None = None
        self.port = self.server_address[1]
        self.timeout = 0.5  # handle_request returns this often, so the wait can end on its own deadline

    def handle_error(self, request: Any, client_address: Any) -> None:  # a broken connection from the browser is not worth a traceback
        return


class _Handler(BaseHTTPRequestHandler):
    server: _Listener
    timeout = 5  # a connection that stalls cannot freeze the wait
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: int, title: str, message: str) -> None:
        text = (f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>{html.escape(title)}</title></head>"
                f"<body style=\"font:16px/1.5 system-ui,sans-serif;max-width:30rem;margin:4rem auto;padding:0 1rem\"><h1 style=\"font-size:1.25rem\">{html.escape(title)}</h1><p>{html.escape(message)}</p></body></html>").encode()
        self.send_response(status)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(text))), ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
                            ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'"), ("Connection", "close")):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(text)

    def do_GET(self) -> None:
        port = self.server.port
        parts = urlsplit(self.path)
        if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}") or parts.path != "/":
            self._send(404, "Not found", "Nothing is here.")
            return
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items() if len(v) == 1}
        if "state" not in query or ("code" not in query and "error" not in query):
            self._send(404, "Not found", "Nothing is here.")
            return
        if not hmac.compare_digest(query["state"].encode(), self.server.state.encode()) or self.server.answer is not None:
            self._send(400, "Not signed in", "This address does not belong to the sign-in that is waiting. Start it again from the terminal.")
            return
        if "error" in query:
            self.server.answer = {"error": query["error"], "error_description": query.get("error_description", "")}
            self._send(200, *_PAGES["denied" if query["error"] == "access_denied" else "failed"])
        else:
            self.server.answer = {"code": query["code"]}
            self._send(200, *_PAGES["ok"])

    do_HEAD = do_GET


def _fail(response: httpx.Response, what: str) -> ApiError:
    try:
        body = response.json()
    except ValueError:
        body = None
    problem = body.get("error") if isinstance(body, dict) else None
    text = body.get("error_description") if isinstance(body, dict) and isinstance(body.get("error_description"), str) else detail_text(body, response.text.strip()[:300] or f"HTTP {response.status_code}")
    kind = AuthError if response.status_code == 401 or problem == "invalid_grant" else ApiError
    return kind(response.status_code, f"{what}{f' ({problem})' if problem else ''}: {text}", body, {k.lower(): v for k, v in response.headers.items()})


def exchange_code(url: str, code: str, verifier: str, redirect_uri: str, *, verify: bool | str = True, transport: httpx.BaseTransport | None = None) -> Tokens:
    """Trade the authorization code for tokens. From the server's own address and with no Origin header, the way the token endpoint wants it."""
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT, verify=verify, transport=transport, follow_redirects=False) as http:
            r = http.post(normalize_url(url) + TOKEN_PATH, data={"grant_type": "authorization_code", "client_id": CLIENT_ID, "code": code, "redirect_uri": redirect_uri,
                                                                  "code_verifier": verifier, "scope": SCOPE}, headers=token_headers())
    except httpx.HTTPError as e:
        raise ConnectionFailed(f"cannot reach {url}: {e or type(e).__name__}") from e
    body = r.json() if r.status_code == 200 and r.content else None
    if r.status_code != 200 or not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
        raise _fail(r, "The server did not accept the sign-in")
    if not isinstance(body.get("refresh_token"), str) or not body["refresh_token"]:
        raise BrowserLoginError("The server gave no refresh token, so the sign-in could not be kept. Ask an administrator whether it supports browser sign-in for programs.")
    expires = body.get("expires_in")
    return Tokens(body["access_token"], body["refresh_token"], float(expires) if isinstance(expires, (int, float)) and not isinstance(expires, bool) else 0.0, str(body.get("scope") or SCOPE))


def revoke(url: str, token: str, *, verify: bool | str = True, transport: httpx.BaseTransport | None = None) -> None:
    """End the sign-in a refresh token belongs to on the server (RFC 7009). Nothing is raised for a token the server no longer knows."""
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT, verify=verify, transport=transport, follow_redirects=False) as http:
            r = http.post(normalize_url(url) + REVOKE_PATH, data={"client_id": CLIENT_ID, "token": token}, headers=token_headers())
    except httpx.HTTPError as e:
        raise ConnectionFailed(f"cannot reach {url}: {e or type(e).__name__}") from e
    if r.status_code != 200:
        raise _fail(r, "The server did not end the sign-in")


def login(url: str, *, open_browser: Callable[[str], bool] | None = webbrowser.open, announce: Callable[[str], None] | None = None, timeout: float = DEFAULT_TIMEOUT,
          verify: bool | str = True, transport: httpx.BaseTransport | None = None) -> Tokens:
    """Run the whole browser sign-in and return the tokens. `open_browser(url)` returns False when no browser could be started (None never tries); `announce(url)` is called
    with the address to open by hand, always before waiting. Raises `BrowserLoginError` when the person denies it or nothing arrives within `timeout` seconds."""
    verifier, challenge = new_pkce()
    state = secrets.token_urlsafe(32)
    listener = _Listener(state)
    try:
        redirect_uri = f"http://127.0.0.1:{listener.port}/"
        address = authorize_url(url, redirect_uri, state, challenge)
        if announce:
            announce(address)
        opened = False
        if open_browser is not None:
            try:
                opened = bool(open_browser(address))
            except Exception:  # noqa: BLE001 - any failure to start a browser just means the person opens the address themselves
                opened = False
        deadline = time.monotonic() + timeout
        while listener.answer is None:
            if time.monotonic() >= deadline:
                raise BrowserLoginError(f"No answer in {int(timeout)} seconds{'' if opened else ' (no browser could be opened: open the address above)'}. Run the command again to retry.")
            listener.handle_request()
        answer = listener.answer
    finally:
        listener.server_close()
    if "error" in answer:
        if answer["error"] == "access_denied":
            raise BrowserLoginError("The sign-in was denied in the browser.")
        raise BrowserLoginError(f"The server refused the sign-in ({answer['error']}): {answer.get('error_description') or 'no reason given'}")
    return exchange_code(url, answer["code"], verifier, redirect_uri, verify=verify, transport=transport)


__all__ = ["Tokens", "authorize_url", "exchange_code", "login", "new_pkce", "revoke"]
