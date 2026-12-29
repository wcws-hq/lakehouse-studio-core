# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The two request layers of diagnostics (pure ASGI, nothing allocated per request beyond one small object).

`ActivityMiddleware` sits just inside the request-id layer: it creates the per-request record (`context.RequestInfo`), watches the response (status, size) and,
when the request ends, queues one activity row (metadata only: time, user, method, route template, status, latency, trace and request ids, response size, hashed
client address, environment, token id, scope denial). Noise rules can skip or sample a route; health checks and the browser-event endpoint are never logged.
A 5xx nobody captured yet is captured here, and a burst of 422s on one route is reported as a warning issue.

`RouteTagMiddleware` is the innermost layer: it learns the route template (known only after routing) and is the single place an exception that escaped a route
is caught, logged, captured, and answered with a 500 that carries `X-Trace-Id` and a reference id. The outer layer does the same for exceptions raised by other
middleware, so no unhandled exception leaves the application unrecorded.
"""
import random
import time
from typing import Any

from starlette.responses import JSONResponse

from app.diagnostics import context, failures
from app.diagnostics import settings as cfg
from app.diagnostics.sink import sink as sink_for

_spikes: dict[str, list[float]] = {}  # route -> [minute, count, last reported minute]


async def _answer_500(info: context.RequestInfo, scope: dict[str, Any], receive: Any, send: Any) -> None:
    body = {"detail": "Something went wrong on the server. Quote the reference ID when you report it.", "code": "internal_error", "trace_id": info.trace_id,
            "request_id": info.request_id}
    await JSONResponse(body, status_code=500)(scope, receive, send)


def _span_error(exc: BaseException) -> None:
    try:
        from opentelemetry import trace

        span = trace.get_current_span()
        span.record_exception(exc)
        span.set_status(trace.Status(trace.StatusCode.ERROR))
    except Exception:  # noqa: BLE001
        pass


class RouteTagMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        info = context.current()
        started = False

        async def watch(message: dict[str, Any]) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, watch)
        except Exception as exc:  # noqa: BLE001 - the one hook for an exception that escaped a route
            if info is not None:
                info.route = context.route_of(scope) or info.route
            failures.unhandled(exc, info)
            _span_error(exc)
            if started or info is None:
                raise
            await _answer_500(info, scope, receive, watch)
        finally:
            if info is not None:
                info.route = context.route_of(scope) or info.route
                client = scope.get("client")
                if client and not info.ip:
                    info.ip = client[0]


class ActivityMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/") or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        info = context.RequestInfo(scope["method"], path)
        from app.ops import tracing

        info.request_id, info.trace_id = tracing.request_id(), tracing.current_trace_id()
        token = context.bind_info(info)
        started = False

        async def watch(message: dict[str, Any]) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                info.status = message["status"]
            elif message["type"] == "http.response.body":
                info.size += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, receive, watch)
        except Exception as exc:  # noqa: BLE001 - raised by a middleware layer below, not by a route
            failures.unhandled(exc, info)
            _span_error(exc)
            if started:
                raise
            info.status = 500
            await _answer_500(info, scope, receive, send)
        finally:
            context.unbind_info(token)
            try:
                _record(info, scope)
            except Exception:  # noqa: BLE001 - recording activity can never fail a request
                pass


def _record(info: context.RequestInfo, scope: dict[str, Any]) -> None:
    s = cfg.get()
    if not s.enabled:
        return
    status = info.status or 499  # no response was sent and nothing raised: the caller went away (nginx's 499)
    route = info.route or context.normalize_path(info.path)
    if status >= 500 and not info.captured:
        failures.capture("server", f"HTTP {status} from {info.method} {route}", source="api", route=route, method=info.method, status=status,
                        duration_ms=(time.perf_counter() - info.started) * 1000)
    if status == 422:
        _count_validation(route, info.method, s.activity.validation_spike_per_minute)
    if not s.activity.enabled or info.path.startswith(cfg.ALWAYS_SKIPPED):
        return
    rule = cfg.noise_rule(info.method, route)
    if rule is not None and (rule[0] == "skip" or random.random() >= rule[1]):
        return
    rec = {"ts": failures.now_ms(), "kind": "request", "user_id": info.user_id, "username": info.username, "method": info.method, "route": route, "status": status,
           "latency_ms": round((time.perf_counter() - info.started) * 1000, 2), "trace_id": info.trace_id, "request_id": info.request_id, "size": info.size,
           "ip": info.ip, "raw_ip": s.activity.store_raw_ip, "environment": failures.environment_name(), "token_id": info.token_id, "scope_denied": info.scope_denied}
    sink_for().activity(rec)


def _count_validation(route: str, method: str, limit: int) -> None:
    minute = int(time.time() // 60)
    key = f"{method} {route}"
    entry = _spikes.get(key)
    if entry is None:
        if len(_spikes) > 2000:
            _spikes.clear()
        entry = _spikes[key] = [minute, 0, -100]
    if entry[0] != minute:
        entry[0], entry[1] = minute, 0
    entry[1] += 1
    if entry[1] >= limit and minute - entry[2] >= 10:
        entry[2] = minute
        failures.capture("server", f"Validation errors spiking on {key}: {int(entry[1])} rejected requests (422) within a minute", source="api.validation", route=route,
                        method=method, status=422, level="warning")
