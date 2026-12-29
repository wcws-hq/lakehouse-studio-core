# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Errors raised by the Lakehouse SDK. Every one derives from `LakehouseError`."""
from __future__ import annotations

from typing import Any


class LakehouseError(Exception):
    """Base class of everything this package raises on purpose."""


class ConnectionFailed(LakehouseError):
    """The server could not be reached (nothing listening, DNS failure, TLS failure, timeout)."""


class BrowserLoginError(LakehouseError):
    """The browser sign-in (`lakehouse login --browser`, `oauth_browser.login`) did not finish: it was denied, timed out, or the browser came back with something other than the answer."""


class ApiError(LakehouseError):
    """The server answered with an error status. `status` is the HTTP status, `detail` the server's message as text,
    `body` the decoded JSON body when there was one and `headers` the response headers."""

    def __init__(self, status: int, detail: str, body: Any = None, headers: dict[str, str] | None = None) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail
        self.body = body
        self.headers = headers or {}


class AuthError(ApiError):
    """401: no credential, an invalid, expired or revoked token, or a wrong password."""


class MfaRequired(AuthError):
    """The password was right but the account has a second factor. Finish the sign-in with `Client.login_mfa(mfa_token, code)`.
    `methods` lists what the account has (`totp`, `passkey`, `recovery`); only `totp` and `recovery` codes can be typed."""

    def __init__(self, mfa_token: str, methods: list[str]) -> None:
        super().__init__(401, "This account needs a second factor: an authenticator code or a recovery code")
        self.mfa_token = mfa_token
        self.methods = methods


class PermissionDenied(ApiError):
    """403: the credential is valid but the account may not do this (role, ACL, read-only or frozen environment)."""


class TokenScopeError(PermissionDenied):
    """403 with code `token_scope`: the API token's scopes do not allow this call. `needs` lists the scope ids that would."""

    @property
    def needs(self) -> list[str]:
        needs = self.body.get("needs") if isinstance(self.body, dict) else None
        return [str(n) for n in needs] if isinstance(needs, list) else []


class NotFound(ApiError):
    """404: the object, route or environment does not exist, or is hidden from this account."""


class ConfirmationRequired(ApiError):
    """428: the environment asks for its name to be typed before this action. `required` is the text to send as `confirm`."""

    @property
    def required(self) -> str | None:
        return self.headers.get("x-confirm-required")


_BY_STATUS: dict[int, type[ApiError]] = {401: AuthError, 403: PermissionDenied, 404: NotFound, 428: ConfirmationRequired}


def detail_text(body: Any, fallback: str) -> str:
    """The message of a FastAPI error body: `detail` is text, or a list of validation problems."""
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list):
        parts = []
        for item in detail:
            if isinstance(item, dict):
                where = ".".join(str(x) for x in item.get("loc", []) if x not in ("body", "query"))
                parts.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
            else:
                parts.append(str(item))
        return "; ".join(parts) or fallback
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        return body["message"]
    return fallback


def api_error(status: int, body: Any, text: str, headers: dict[str, str]) -> ApiError:
    """The most specific `ApiError` for a response."""
    kind = TokenScopeError if status == 403 and isinstance(body, dict) and body.get("code") == "token_scope" else _BY_STATUS.get(status, ApiError)
    return kind(status, detail_text(body, text.strip()[:300] or f"HTTP {status}"), body, headers)
