# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared httpx plumbing for providers that talk to a plain REST API with a bearer token."""
from typing import Any, Callable

import httpx

from app.cloud.providers.base import ProviderError

TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_CODES = {400: "invalid", 401: "auth", 403: "permission", 404: "not_found", 409: "invalid", 422: "invalid", 429: "quota"}


def client(base_url: str, headers: dict[str, str]) -> httpx.Client:
    return httpx.Client(base_url=base_url, headers={"Accept": "application/json", **headers}, timeout=TIMEOUT)


def call(c: httpx.Client, method: str, path: str, *, json: Any = None, params: Any = None,
         message: Callable[[Any], str | None] | None = None) -> Any:
    """One API call. Returns the parsed JSON body (None for an empty body) or raises ProviderError carrying the
    provider's own error message (`message(body)` extracts it from the error body, else the status text is used)."""
    try:
        r = c.request(method, path, json=json, params=params)
    except httpx.TransportError as e:
        raise ProviderError(f"cannot reach {c.base_url.host}: {e}", "network") from e
    try:
        body = r.json() if r.content else None
    except ValueError:
        body = None
    if r.is_success:
        return body
    detail = (message(body) if message and body is not None else None) or (r.text[:300].strip() or r.reason_phrase)
    raise ProviderError(f"{c.base_url.host} answered {r.status_code}: {detail}", _CODES.get(r.status_code, "api"))
