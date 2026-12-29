# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Security response headers for every HTTP response the API (and the control-plane proxy) sends.

Pure ASGI on purpose: it rewrites only the `http.response.start` message, so streaming bodies (SSE, downloads) pass through untouched.
A header the handler already set is never replaced. Hosted-app proxy routes serve other people's HTML, so they only get a
`frame-ancestors` limited to the frontend origins (the Apps page previews them in an iframe) and none of the other headers.
"""
import re
from typing import Any

from app.auth import config as auth_config

# Behind the control-plane proxy the same route is also reachable as /__env/<slug>/api/apps/...
_APP_PROXY = re.compile(r"^(?:/__env/[^/]+)?/api/apps/[^/]+/proxy(?:/|$)")
_HSTS = b"max-age=31536000"


def _app_proxy_headers() -> dict[bytes, bytes]:
    ancestors = " ".join(auth_config.allowed_origins()) or "'none'"
    return {b"content-security-policy": f"frame-ancestors {ancestors}".encode()}


def _api_headers(path: str, content_type: bytes) -> dict[bytes, bytes]:
    html = content_type.lower().startswith(b"text/html")
    headers = {
        b"x-content-type-options": b"nosniff",
        b"x-frame-options": b"DENY",
        b"referrer-policy": b"no-referrer",
        # HTML the API serves itself (Swagger UI, the SAML auto-submit form) needs scripts, so only framing is restricted there.
        b"content-security-policy": b"frame-ancestors 'none'" if html else b"default-src 'none'; frame-ancestors 'none'",
    }
    if path.startswith("/api/auth/") or content_type.lower().startswith(b"application/json"):
        headers[b"cache-control"] = b"no-store"
    return headers


class SecurityHeadersMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        https = scope.get("scheme") == "https"

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                raw = list(message.get("headers", []))
                present = {k.lower() for k, _ in raw}
                content_type = next((v for k, v in raw if k.lower() == b"content-type"), b"")
                added = _app_proxy_headers() if _APP_PROXY.match(path) else _api_headers(path, content_type)
                if https:
                    added[b"strict-transport-security"] = _HSTS
                raw.extend((k, v) for k, v in added.items() if k not in present)
                message = {**message, "headers": raw}
            await send(message)

        await self.app(scope, receive, send_with_headers)
