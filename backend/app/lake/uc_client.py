# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Thin REST client for the managed Unity Catalog OSS server (api/2.1/unity-catalog)."""
from typing import Any, Callable
from urllib.parse import quote

import httpx

from app.engines.base import EngineError
from app.lake import uc_server


class UCError(EngineError):
    """The UC server answered with an error, or could not be reached."""

    def __init__(self, message: str, status: int = 502, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


_listeners: list[Callable[[], None]] = []


def on_change(fn: Callable[[], None]) -> None:
    """Call `fn` after every successful request that changes the server (POST, PATCH, PUT, DELETE)."""
    _listeners.append(fn)


def request(method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None, timeout: float = 30.0, api: str | None = None) -> Any:
    """Call the UC server this workspace uses (its attached metastore's, else its own sidecar), or the server at `api` (the account console
    talks to metastores a workspace is not attached to)."""
    try:
        r = httpx.request(method, f"{api or uc_server.target().api}/{path.lstrip('/')}", params={k: v for k, v in (params or {}).items() if v is not None},
                          json=body, timeout=timeout)
    except httpx.ConnectError as e:
        raise UCError("The Unity Catalog server is not running. Start it from Catalog > Unity Catalog (OSS), Compute > Engines or, for a shared metastore, the account console.", 503) from e
    except httpx.HTTPError as e:
        raise UCError(f"Unity Catalog request failed: {e}", 502) from e
    if r.status_code >= 400:
        try:
            doc = r.json()
            raise UCError(doc.get("message") or r.text, r.status_code, doc.get("error_code"))
        except ValueError:
            raise UCError(r.text or f"HTTP {r.status_code}", r.status_code) from None
    if method != "GET":
        for fn in _listeners:
            fn()
    if not r.content:
        return None
    try:
        return r.json()
    except ValueError:
        return r.text


def listing(path: str, key: str, params: dict[str, Any] | None = None, api: str | None = None) -> list[dict]:
    """Every item of a paginated list endpoint."""
    out: list[dict] = []
    token: str | None = None
    while True:
        doc = request("GET", path, params={**(params or {}), "page_token": token}, api=api)
        out.extend(doc.get(key) or [])
        token = doc.get("next_page_token")
        if not token:
            return out


def seg(name: str) -> str:
    return quote(name, safe="")
