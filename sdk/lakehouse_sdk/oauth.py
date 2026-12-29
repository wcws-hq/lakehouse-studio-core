# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OAuth 2.0 token sources: the access token comes from `{url}/oidc/v1/token`, lazily, and is refreshed on its own.

`ClientCredentials` (a service principal's client id and secret) and `UserCredentials` (a person's refresh token from the browser sign-in, `oauth_browser.login`) are
`httpx.Auth`s, so they cover every request of a `Client`, including the generated client that shares its connection. The token is fetched with the first request that needs
one, kept until 60 seconds before it expires, and fetched again after that. All threads share one token: while one of them fetches a new one the others wait for it and use the
result. A request answered 401 is repeated once with a freshly fetched token (the server may have revoked the one in use), except when its body is a stream that cannot be
sent again; the 401 then reaches the caller.

The token request goes to the server's own address, never under an `/__env/<slug>` prefix, carries no Origin header (the endpoint refuses browser requests) and uses a client
secret only in an HTTP Basic header.

A person's refresh token rotates: every refresh returns a new one and the old one stops working, and presenting an old one again ends the whole sign-in on the server (it can
only happen when two holders exist). So the new token is saved before it is used. With a `TokenStore` (the saved profile, `config.profile_store`) a refresh also takes the
store's lock across processes and starts from the token the store holds, so a CLI command and a script that share a profile never use one token twice.
"""
from __future__ import annotations

import base64
import threading
import time
from collections.abc import Generator
from contextlib import AbstractContextManager, nullcontext
from typing import Any, Protocol

import httpx

from ._version import __version__
from .errors import ApiError, AuthError, detail_text

TOKEN_PATH = "/oidc/v1/token"
REVOKE_PATH = "/oidc/v1/revoke"
CLIENT_ID = "lakehouse-cli"  # the one public client of the browser sign-in
REFRESH_MARGIN = 60.0  # seconds before expiry at which a token counts as expired
_TIMEOUT = httpx.Timeout(30.0)


class TokenStore(Protocol):
    """Where a person's refresh token is kept between runs."""

    def lock(self) -> AbstractContextManager[Any]: ...
    def load(self) -> str | None: ...
    def save(self, refresh_token: str) -> None: ...


def token_headers() -> dict[str, str]:
    return {"Accept": "application/json", "User-Agent": f"lakehouse-sdk/{__version__}"}


class _TokenAuth(httpx.Auth):
    # error codes of the token endpoint that mean "this credential is no good" (an AuthError) whatever the status; a 401 always is
    auth_error_codes: frozenset[str] = frozenset()
    failure = "OAuth sign-in failed"

    def __init__(self, url: str, clock: Any = None) -> None:
        self._url = url.rstrip("/") + TOKEN_PATH
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._token: str | None = None
        self._deadline = 0.0

    def _fresh(self) -> str | None:
        token = self._token
        return token if token is not None and self._clock() < self._deadline - REFRESH_MARGIN else None

    def _fetch(self) -> Generator[httpx.Request, httpx.Response, str]:
        """Get a new access token: yield the token request, return the token."""
        raise NotImplementedError
        yield  # pragma: no cover  (makes this a generator)

    def _request(self, data: dict[str, str], headers: dict[str, str] | None = None) -> httpx.Request:
        return httpx.Request("POST", self._url, data=data, headers={**token_headers(), **(headers or {})}, extensions={"timeout": _TIMEOUT.as_dict()})

    def _accept(self, response: httpx.Response) -> dict[str, Any]:
        """The token response body, or the error the endpoint gave."""
        response.read()  # the token answer only: setting `requires_response_body` would read every streamed response of the client into memory
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code != 200 or not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
            problem = body.get("error") if isinstance(body, dict) else None
            text = body.get("error_description") if isinstance(body, dict) and isinstance(body.get("error_description"), str) else detail_text(body, response.text.strip()[:300] or f"HTTP {response.status_code}")
            kind = AuthError if response.status_code == 401 or problem in self.auth_error_codes else ApiError
            raise kind(response.status_code, f"{self.failure}{f' ({problem})' if problem else ''}: {text}", body, {k.lower(): v for k, v in response.headers.items()})
        return body

    def _keep(self, body: dict[str, Any]) -> str:
        lifetime = body.get("expires_in")
        self._token = body["access_token"]
        self._deadline = self._clock() + (float(lifetime) if isinstance(lifetime, (int, float)) and not isinstance(lifetime, bool) and lifetime > 0 else 0.0)
        return self._token

    @staticmethod
    def _replayable(request: httpx.Request) -> bool:
        try:
            request.content
        except httpx.RequestNotRead:
            return False
        return True

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        token = self._fresh()
        if token is None:
            with self._lock:  # one fetch at a time: the threads that waited find the token the first one got
                token = self._fresh()
                if token is None:
                    token = yield from self._fetch()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code != 401 or not self._replayable(request):
            return
        with self._lock:
            if self._token == token:
                self._token = None  # the server no longer accepts it, even if it has not expired
            fresh = self._fresh()
            if fresh is None:
                fresh = yield from self._fetch()
        request.headers["Authorization"] = f"Bearer {fresh}"
        yield request


class ClientCredentials(_TokenAuth):
    """A service principal: its client id and one of its OAuth secrets."""

    def __init__(self, url: str, client_id: str, client_secret: str, *, clock: Any = None) -> None:
        super().__init__(url, clock)
        self._basic = "Basic " + base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self.client_id = client_id

    def _fetch(self) -> Generator[httpx.Request, httpx.Response, str]:
        response = yield self._request({"grant_type": "client_credentials", "scope": "all-apis"}, {"Authorization": self._basic})
        return self._keep(self._accept(response))


class UserCredentials(_TokenAuth):
    """A person who signed in in the browser: acts as them with their roles, from the refresh token of `oauth_browser.login`. Pass `access_token` and `expires_in` (the answer of
    that sign-in) to use the first access token without a refresh. Raises `AuthError` ("sign in again") when the server ended the sign-in: it was revoked under Settings, ran 30 days
    without use, the person was deactivated, or a refresh token was used twice."""

    auth_error_codes = frozenset({"invalid_grant", "invalid_client"})
    failure = "Browser sign-in failed"

    def __init__(self, url: str, refresh_token: str, *, store: TokenStore | None = None, access_token: str | None = None, expires_in: float | None = None, clock: Any = None) -> None:
        super().__init__(url, clock)
        self._refresh = refresh_token
        self._spent: set[str] = set()  # refresh tokens this object already used: never offered again, even when the store still holds one of them
        self._store = store
        if access_token:
            self._keep({"access_token": access_token, "expires_in": expires_in})

    @property
    def refresh_token(self) -> str:
        """The refresh token to use next (it changes with every refresh)."""
        return self._refresh

    def _current(self) -> str:
        stored = self._store.load() if self._store else None
        return stored if stored and stored not in self._spent else self._refresh  # another process may have rotated it since: its token is the live one

    def _fetch(self) -> Generator[httpx.Request, httpx.Response, str]:
        with self._store.lock() if self._store else nullcontext():
            used = self._current()
            response = yield self._request({"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": used})
            self._spent.add(used)
            body = self._accept(response)
            rotated = body.get("refresh_token")
            if isinstance(rotated, str) and rotated:
                self._refresh = rotated  # in memory first: if saving fails the next refresh in this process still uses the live token
                if self._store:
                    self._store.save(rotated)
            return self._keep(body)
