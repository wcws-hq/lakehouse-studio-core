# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Diagnostics for the control-plane proxy (the process the browser talks to).

The proxy forwards most requests to an environment instance, which records them itself. What only the proxy sees is recorded here, in the diagnostics store of the
environment the caller was working in: the requests it answers on its own (sign-in, sessions, environments, account console), its refusals (401, 403, a stopped
or starting instance, a 502), and any exception that escapes it. The proxy loads no settings: defaults apply (the noise rules, no raw addresses).
"""
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from app.diagnostics import context, failures
from app.diagnostics import db
from app.diagnostics import settings as cfg
from app.diagnostics.sink import sink as sink_for

FORWARDED = "diag_forwarded"


def mark_forwarded(scope: dict[str, Any]) -> None:
    """Called by the proxy once an instance has answered: that request is recorded by the instance."""
    scope.setdefault("state", {})[FORWARDED] = True


class ProxyObserver:
    def __init__(self, app: Any, target: Callable[[dict[str, Any]], tuple[str, Path | None]]) -> None:
        self.app = app
        self.target = target

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/") or scope["method"] == "OPTIONS" or path == "/api/health":
            return await self.app(scope, receive, send)
        info = context.RequestInfo(scope["method"], path)
        info.request_id = secrets.token_hex(8)
        client = scope.get("client")
        info.ip = client[0] if client else None
        token = context.bind_info(info)

        async def watch(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                info.status = message["status"]
            elif message["type"] == "http.response.body":
                info.size += len(message.get("body", b""))
            await send(message)

        error: BaseException | None = None
        try:
            await self.app(scope, receive, watch)
        except Exception as exc:  # noqa: BLE001 - recorded, then raised again for uvicorn exactly as before
            error = exc
            raise
        finally:
            context.unbind_info(token)
            try:
                self._record(scope, info, error)
            except Exception:  # noqa: BLE001 - observing must never fail a request
                pass

    def _record(self, scope: dict[str, Any], info: context.RequestInfo, error: BaseException | None) -> None:
        slug, root = self.target(scope)
        if root is None or ((scope.get("state") or {}).get(FORWARDED) and error is None):
            return
        target = db.path_at(root)
        if error is not None and type(error).__name__ == "LocalProtocolError":
            error = None  # the caller abandoned an upload half way (a page closing with a request in flight): not a failure of ours
        status = info.status or (500 if error else 499)
        route = context.normalize_path(info.path)
        if error is not None or (status >= 500 and not (scope.get("state") or {}).get("diag_shed")):  # a refusal by the gate or the hash slots is load shedding doing its job, not a failure
            failures.capture_to(target, "server", error if error is not None else f"HTTP {status} from the proxy for {info.method} {route}", source="control-plane", environment=slug,
                               route=route, method=info.method, status=status, request_id=info.request_id, ip=info.ip, user_id=info.user_id, username=info.username,
                               duration_ms=(time.perf_counter() - info.started) * 1000)
        if info.path.startswith(cfg.ALWAYS_SKIPPED):
            return
        rule = cfg.noise_rule(info.method, route)
        if rule is not None and (rule[0] == "skip" or secrets.randbelow(1000) >= int(rule[1] * 1000)):
            return
        sink_for(target).activity({"ts": failures.now_ms(), "kind": "request", "user_id": info.user_id, "username": info.username, "method": info.method, "route": route,
                                   "status": status, "latency_ms": round((time.perf_counter() - info.started) * 1000, 2), "request_id": info.request_id, "size": info.size,
                                   "ip": info.ip, "raw_ip": False, "environment": slug, "token_id": info.token_id, "scope_denied": info.scope_denied})
