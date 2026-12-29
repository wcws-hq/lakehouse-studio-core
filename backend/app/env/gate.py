# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Instance-side ASGI gate: the outermost middleware of an environment's API process.

Refuses every request and WebSocket that does not carry a valid `X-Lakehouse-Proxy` claim for this environment (a direct hit on the
instance port), then restores the request as the browser made it: the original Host and scheme, the real client address, and a root
path of `/__env/<slug>`. The root path makes `request.base_url` point back at the proxy scoped to this environment, which is where
notebook kernels, hosted apps and webhook URLs must call; the proxy strips that prefix again. The claim itself is stored in
`scope["state"]["proxy"]` for the auth middleware and removed from the headers, so hosted app code never sees it.
"""
from typing import Any

from starlette.responses import JSONResponse

from app.account import ip_access
from app.env import signing
from app.paths import env_slug

ROOT_PREFIX = "/__env/"


def _find(scope: dict[str, Any], name: str) -> str | None:
    for k, v in scope["headers"]:
        if k.decode("latin-1").lower() == name:
            return v.decode("latin-1")
    return None


class EnvGateMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        slug = env_slug()
        assert slug is not None, "EnvGateMiddleware is only installed under the launcher"
        claim = signing.verify(_find(scope, signing.HEADER), slug)
        if claim is None:
            if scope["type"] == "websocket":
                await receive()
                return await send({"type": "websocket.close", "code": 4403})
            return await JSONResponse(
                {"detail": f"The {slug} environment only accepts requests that come through the Lakehouse proxy.", "code": "direct_access_denied"},
                status_code=403)(scope, receive, send)
        if claim.get("edge"):
            # defence in depth: the proxy already judged this address; an instance judges the one in the signed claim again, so a request that reached it some other way with a
            # valid claim (a bug in the proxy's routing, a replayed claim from another address) is still refused by the account's IP access lists
            denied = ip_access.check(claim.get("client"), scope["path"])
            if denied:
                if scope["type"] == "websocket":
                    await receive()
                    return await send({"type": "websocket.close", "code": 4403})
                return await JSONResponse(denied[1], status_code=denied[0])(scope, receive, send)
        headers = [(k, v) for k, v in scope["headers"] if k not in (b"host", signing.HEADER.encode())]
        headers.append((b"host", str(claim.get("host") or "localhost").encode("latin-1")))
        scope = {**scope, "headers": headers, "root_path": f"{ROOT_PREFIX}{slug}", "scheme": claim.get("scheme") or scope.get("scheme"),
                 "client": (claim.get("client") or "127.0.0.1", 0), "state": {**(scope.get("state") or {}), "proxy": claim}}
        await self.app(scope, receive, send)
